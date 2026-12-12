"""Deterministic demo scenarios for the dashboard (in-memory, no real effects)."""

from __future__ import annotations

import threading
from typing import Any

from .identity import IntentConflict
from .models import ProcessInterrupted
from .runtime import ReconcileRuntime

SCENARIOS = [
    "payment_success",
    "payment_lost_response",
    "payment_timeout_before",
    "payment_crash_recovery",
    "notification_lost_response",
    "duplicate_request",
    "conflicting_payload",
]


class DemoRunner:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.runtime = ReconcileRuntime(":memory:")

    def _reset_locked(self) -> None:
        old = self.runtime
        self.runtime = ReconcileRuntime(":memory:")
        old.ledger.close()

    def reset(self) -> None:
        with self._lock:
            self._reset_locked()

    def close(self) -> None:
        with self._lock:
            self.runtime.ledger.close()

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self.runtime.status()

    def operations(self) -> dict[str, Any]:
        with self._lock:
            return self.runtime.operations()

    def human_queue(self) -> dict[str, Any]:
        with self._lock:
            return self.runtime.human_queue()

    def resolve_operation(
        self, operation_id: str, confirmed: bool, note: str
    ) -> dict[str, Any]:
        with self._lock:
            return self.runtime.resolve_operation(operation_id, confirmed, note)

    def run(self, name: str) -> dict[str, Any]:
        if name not in SCENARIOS:
            raise ValueError(f"unknown scenario {name!r}")
        with self._lock:
            return self._run_locked(name)

    def _run_locked(self, name: str) -> dict[str, Any]:
        self._reset_locked()
        runtime = self.runtime
        extra: dict[str, Any] = {}

        if name == "payment_success":
            begun = runtime.begin_refund("cust-1", "acct-9", 25.0, "demo-success")
            snap = runtime.execute(begun["operation_token"])

        elif name == "payment_lost_response":
            begun = runtime.begin_refund("cust-1", "acct-9", 25.0, "demo-lost")
            runtime.schedule_fault("refund_payment", "timeout_after")
            snap = runtime.execute(begun["operation_token"])

        elif name == "payment_timeout_before":
            begun = runtime.begin_refund("cust-2", "acct-8", 40.0, "demo-before")
            runtime.schedule_fault("refund_payment", "timeout_before")
            snap = runtime.execute(begun["operation_token"])
            extra["retry_decision"] = runtime.retry(begun["operation_token"])
            snap = runtime.execute(begun["operation_token"])

        elif name == "payment_crash_recovery":
            begun = runtime.begin_refund("cust-3", "acct-7", 15.0, "demo-crash")
            runtime.schedule_fault("refund_payment", "crash_after")
            try:
                runtime.execute(begun["operation_token"])
            except ProcessInterrupted:
                pass
            extra["recovered"] = runtime.recover()["recovered"]
            snap = runtime.verify(begun["operation_token"])

        elif name == "notification_lost_response":
            begun = runtime.begin_notification("msg-1", "chan-1", "demo-notify")
            runtime.schedule_fault("send_external_notification", "timeout_after")
            snap = runtime.execute(begun["operation_token"])
            extra["retry_decision"] = runtime.retry(begun["operation_token"])

        elif name == "duplicate_request":
            begun = runtime.begin_refund("cust-4", "acct-6", 10.0, "demo-duplicate")
            runtime.execute(begun["operation_token"])
            snap = runtime.execute(begun["operation_token"])
            extra["note"] = "second execute reuses the same operation; no second effect"

        else:  # conflicting_payload
            begun = runtime.begin_refund("cust-5", "acct-5", 20.0, "demo-conflict")
            snap = runtime.get(begun["operation_token"])
            try:
                runtime.begin_refund("cust-5", "acct-5", 999.0, "demo-conflict")
            except IntentConflict as exc:
                extra["conflict_error"] = str(exc)

        return {
            "scenario": name,
            "begin": begun,
            "result": snap,
            "status": runtime.status(),
            "queue": runtime.human_queue()["queue"],
            "extra": extra,
        }
